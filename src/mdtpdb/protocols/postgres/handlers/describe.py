# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL prepared-statement Describe handler."""

from __future__ import annotations

import re
from typing import Callable

import pyarrow as pa

from mdtpdb.dml.scheduler.queue import parse_dml
from mdtpdb.runtime.logger import log
from mdtpdb.system_views.sessions import is_system_query
from mdtpdb.protocols.postgres.handlers.info import _info_call
from mdtpdb.protocols.postgres.parsing import (
    _bind_sql_params,
    _cancel_target,
    _dml_wal_reset_call,
    _empty_dml_result,
    _is_client_setting,
    _is_comment_only,
    _kill_target,
    _query_call,
    catalog_fallback_table,
)
from mdtpdb.protocols.postgres.text import empty_reader, first_line, split_sqlstate, strip_sql_comments
from mdtpdb.sql.rewrite import RewriteError


class DescribeCommandMixin:
    """Connection mixin for PostgreSQL Describe."""

    def _handle_describe(
        self,
        sql: str,
        callback: Callable[..., None],
        depth: int = 0,
        query_args=None,
    ) -> None:
        """Return only result metadata for a prepared statement."""
        # DBeaver re-parses the same SQL on scroll while the previous portal
        # is still suspended. Its Describe only needs the schema; running
        # another query here would compete with the old stream. Return the
        # cached schema and let the new Execute cancel the old stream.
        if (
            self._session_query_active
            and self._active_sql == sql
            and self._active_schema is not None
        ):
            table = pa.Table.from_batches([], schema=self._active_schema)
            log.info("pg: describe uses cached schema")
            self.send_reader(self._arrow_reader(table), callback)
            return
        if _is_comment_only(sql):
            self.send_reader(empty_reader(), callback)
            return

        # Leading comments are common in DBeaver scripts. Classify the
        # statement by its first real keyword, not by "--" / "/*".
        text = strip_sql_comments(sql).strip().rstrip(";").strip()
        if _dml_wal_reset_call(text) is not None:
            table = pa.table(
                {
                    "status": pa.array([], type=pa.string()),
                    "archived_path": pa.array([], type=pa.string()),
                    "canceled_jobs": pa.array([], type=pa.int64()),
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
            return
        try:
            dml_spec = parse_dml(
                text,
                self.server.metadata,
                self.user,
                self.database,
                temp_tables=self._temp_tables,
            )
            if dml_spec is None and re.search(r"\$\d+", text):
                dml_spec = parse_dml(
                    re.sub(r"\$\d+", "NULL", text),
                    self.server.metadata,
                    self.user,
                    self.database,
                    temp_tables=self._temp_tables,
                )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        if dml_spec is not None:
            self.send_reader(
                self._arrow_reader(_empty_dml_result()), callback
            )
            return
        lowered = text.lower()
        first = lowered.split(None, 1)[0] if lowered else ""

        if _kill_target(sql) is not None:
            self.send_reader(empty_reader(), callback)
            return

        info_call = _info_call(sql)
        if info_call is not None:
            try:
                table = self._info_table(*info_call)
            except Exception as exc:
                self.server.record_error()
                code, message = split_sqlstate(first_line(exc))
                callback(("ERROR", code, message), is_error=True)
                return
            self.send_reader(self._arrow_reader(table), callback)
            return

        # A prepared SELECT mdp_query(...) describes the inner query.
        raw_query = _query_call(sql)
        if raw_query is not None:
            if depth >= 2:
                self.send_reader(empty_reader(), callback)
                return
            self._handle_describe(raw_query, callback, depth + 1)
            return

        try:
            if _cancel_target(sql) is not None or _is_client_setting(sql):
                self.send_reader(empty_reader(), callback)
                return

            if is_system_query(sql):
                try:
                    table = self.server.system_query(sql, self.user)
                except RewriteError as exc:
                    self.server.record_error()
                    callback(("ERROR", exc.code, str(exc)), is_error=True)
                    return
                self.send_reader(self._arrow_reader(table), callback)
                return

            if first in ("select", "with", "values"):
                # A second DBeaver window can start Describe while the first
                # table's Flight stream is still suspended.  Running LIMIT 0
                # in that same one-query Flight session competes with the old
                # stream (and could read the old result).  Move the new query
                # to a fresh session before asking for its schema.
                if self._session_query_active:
                    self._replace_flight_session()
                # Execute the query with LIMIT 0: schema is preserved, but no
                # rows are materialized and no side effects happen.
                describe_sql = text
                if query_args:
                    describe_sql = _bind_sql_params(text, query_args)
                table = self._execute(
                    "select * from (\n"
                    f"{describe_sql}\n"
                    ") as _mdp_describe limit 0"
                )
            elif first in ("show", "describe", "explain", "summarize"):
                table = self._execute(text)
            else:
                # CREATE/DROP/INSERT/UPDATE/DELETE/SET/... have no result
                # columns; the real execution happens in the second call.
                self.send_reader(empty_reader(), callback)
                return
        except Exception as exc:
            fallback = catalog_fallback_table(sql)
            if fallback is not None:
                log.info("pg: catalog fallback (describe): %s", exc)
                self.send_reader(self._arrow_reader(fallback), callback)
                return
            log.info("pg: describe failed: %s", exc)
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        if first in ("select", "with", "values") and not table.schema:
            # A SELECT with no RowDescription fields followed by rows is a
            # protocol violation: pgJDBC reports "resultset tuples, but no
            # field structure" and the unread stream desynchronizes the
            # connection. Fail explicitly instead of sending that frame.
            self.server.record_error()
            callback(("ERROR", "XX000", "query returned no field structure"), is_error=True)
            return

        self.send_reader(self._arrow_reader(table), callback)
