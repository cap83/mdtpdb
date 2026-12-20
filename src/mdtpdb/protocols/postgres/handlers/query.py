# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL query dispatch handler."""

from __future__ import annotations

from typing import Callable

import pyarrow as pa

from mdtpdb.catalog.api.commands import (
    CommandError,
    parse_command,
    parse_create_table_as,
)
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.password_policy import before_password_change_allowed
from mdtpdb.protocols.postgres.pg_settings import settings_query
from mdtpdb.runtime.resources import ResourceLimitError, parse_resource_setting
from mdtpdb.system_views.sessions import is_system_query
from mdtpdb.protocols.postgres.handlers.info import _info_call, _pg_database_only_query
from mdtpdb.protocols.postgres.handlers.introspection import _type_info_oid, _viewdef_call
from mdtpdb.protocols.postgres.parsing import (
    _CURRENT_SCHEMA,
    _backup_metadata_call,
    _bind_sql_params,
    _cancel_target,
    _deallocate_tag,
    _dml_result_table,
    _dml_wal_reset_call,
    _default_privileges_call,
    _import_call,
    _is_client_setting,
    _is_comment_only,
    _kill_target,
    _query_call,
    _show_setting,
    _temp_table_ddl,
    _discard_tag,
    _transaction_tag,
    catalog_fallback_table,
    unknown_catalog_relation,
)
from mdtpdb.protocols.postgres.handlers.roles import _role_command, _user_command
from mdtpdb.protocols.postgres.handlers.session import _is_transaction_control
from mdtpdb.protocols.postgres.text import empty_reader as _empty_reader
from mdtpdb.protocols.postgres.text import first_line as _first_line
from mdtpdb.protocols.postgres.text import redact_sql as _redact_sql
from mdtpdb.protocols.postgres.text import split_sqlstate as _split_sqlstate
from mdtpdb.sql.rewrite import RewriteError


class QueryCommandMixin:
    """Connection mixin for the main SQL dispatch path."""

    def _handle_query(
        self,
        sql: str,
        callback: Callable[..., None] = lambda *a, **k: None,
        **kwargs,
    ) -> None:
        log.info("pg: query user=%s sql=%s", self.user, _redact_sql(sql.strip()))
        self.server.record_query()
        temp_effect = (
            None if kwargs.get("do_describe") else _temp_table_ddl(sql)
        )

        viewdef = _viewdef_call(sql)
        if viewdef is not None:
            self._handle_viewdef(viewdef, callback)
            return

        type_oid = _type_info_oid(sql, kwargs.get("query_args"))
        if type_oid is not None:
            self._handle_type_info(type_oid, callback)
            return

        user_command = _user_command(sql)
        if user_command is not None:
            if kwargs.get("do_describe"):
                self.send_reader(_empty_reader(), callback)
                return
            self._handle_user_command(user_command, callback)
            return

        if (
            self.server.user_must_change_password(self.user)
            and not before_password_change_allowed(sql)
        ):
            self.server.record_error()
            callback(
                (
                    "ERROR",
                    "28000",
                    "password change required: "
                    "ALTER USER current_user WITH PASSWORD '<new password>'",
                ),
                is_error=True,
            )
            return

        role_command = _role_command(sql)
        if role_command is not None:
            if kwargs.get("do_describe"):
                self.send_reader(
                    self._arrow_reader(
                        pa.table(
                            {
                                "command": pa.array([], type=pa.string()),
                                "role": pa.array([], type=pa.string()),
                                "user": pa.array([], type=pa.string()),
                                "result": pa.array([], type=pa.string()),
                            }
                        )
                    ),
                    callback,
                )
                return
            self._handle_role_command(role_command, callback)
            return

        # DBeaver may send a trailing `-- comment` as its own extended-protocol
        # statement. PostgreSQL treats that as an empty query, not as a syntax
        # error, so answer with an empty result.
        if _is_comment_only(sql):
            self.send_reader(_empty_reader(), callback)
            return

        if _pg_database_only_query(sql):
            self._handle_pg_database(sql, callback)
            return

        settings = settings_query(sql)
        if settings is not None:
            if kwargs.get("do_describe"):
                settings = settings.slice(0, 0)
            self.send_reader(self._arrow_reader(settings), callback)
            return

        if unknown_catalog_relation(sql):
            stub = catalog_fallback_table(sql)
            if stub is not None:
                log.info("pg: unknown catalog relation stub")
                self.send_reader(self._arrow_reader(stub), callback)
                return

        # Prepared statements call the handler twice: first to describe the
        # result (do_describe=True), then to execute. The describe phase must
        # not run DDL/DML or other side-effecting statements.
        backup_path = _backup_metadata_call(sql)
        if backup_path is not None:
            if kwargs.get("do_describe"):
                self.send_reader(
                    self._arrow_reader(
                        pa.table(
                            {
                                "path": pa.array([], type=pa.string()),
                                "size_bytes": pa.array([], type=pa.int64()),
                                "source_database": pa.array([], type=pa.string()),
                                "snapshot_version": pa.array([], type=pa.int64()),
                            }
                        )
                    ),
                    callback,
                )
                return
            self._handle_backup_metadata(backup_path, callback)
            return

        import_call = _import_call(sql)
        if import_call is not None:
            if kwargs.get("do_describe"):
                # Prepared clients need the result shape, but must not run the
                # import during Describe.
                self.send_reader(
                    self._arrow_reader(
                        pa.table(
                            {
                                "database": pa.array([], type=pa.string()),
                                "schemas": pa.array([], type=pa.int64()),
                                "tables": pa.array([], type=pa.int64()),
                                "rows": pa.array([], type=pa.int64()),
                                "views_skipped": pa.array([], type=pa.int64()),
                                "location": pa.array([], type=pa.string()),
                            }
                        )
                    ),
                    callback,
                )
                return
            self._handle_import_duckdb(*import_call, callback)
            return

        if kwargs.get("do_describe"):
            self._handle_describe(
                sql, callback, query_args=kwargs.get("query_args")
            )
            return

        reset_confirm = _dml_wal_reset_call(sql)
        if reset_confirm is not None:
            if reset_confirm != "RESET":
                self.server.record_error()
                callback(
                    (
                        "ERROR",
                        "22023",
                        "mdp_dml_wal_reset requires the literal 'RESET'",
                    ),
                    is_error=True,
                )
                return
            if not self.server.is_superuser(self.user):
                self.server.record_error()
                callback(
                    (
                        "ERROR",
                        "42501",
                        "DML WAL reset requires superuser",
                    ),
                    is_error=True,
                )
                return
            try:
                result = self.server.reset_dml_wal(self.user)
            except RewriteError as exc:
                self.server.record_error()
                callback(("ERROR", exc.code, str(exc)), is_error=True)
                return
            table = pa.table(
                {
                    "status": [result["status"]],
                    "archived_path": [result["archived_path"]],
                    "canceled_jobs": [result["canceled_jobs"]],
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
            return

        if (
            temp_effect is not None
            and temp_effect[0] == "drop"
            and temp_effect[1] in self._temp_tables
        ):
            self._handle_temp_drop(sql, temp_effect[1], callback)
            return

        try:
            command = parse_command(sql)
        except CommandError as exc:
            self.server.record_error()
            callback(("ERROR", "42601", str(exc)), is_error=True)
            return

        # Catalog commands run in the parent process: it owns the
        # catalog and publishes a new snapshot after a change.
        if command is not None:
            self._handle_catalog(command, callback, sql=sql)
            return

        # `CREATE TABLE ... AS SELECT` promotes a session result (often a
        # temporary table) into a permanent catalog table.
        create_as = parse_create_table_as(sql)
        if create_as is not None:
            self._handle_create_table_as(create_as, callback)
            return

        try:
            dml_sql = _bind_sql_params(sql, kwargs.get("query_args"))
            dml_job = self.server.submit_dml(
                dml_sql,
                self.user,
                self.database,
                temp_tables=self._temp_tables,
            )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        if dml_job is not None:
            self.send_reader(
                self._arrow_reader(_dml_result_table(dml_job)), callback
            )
            return

        if _is_client_setting(sql):
            self.send_reader(_empty_reader(), callback)
            return

        # riffq answers current_schema() with pg_catalog; DBeaver uses it to
        # pick the initial schema, so report the session default instead.
        if _CURRENT_SCHEMA.match(sql):
            table = pa.table({"current_schema": ["public"]})
            self.send_reader(self._arrow_reader(table), callback)
            return

        show_setting = _show_setting(sql)
        if show_setting is not None:
            column, value = show_setting
            self.send_reader(
                self._arrow_reader(pa.table({column: [value]})),
                callback,
            )
            return

        info_call = _info_call(sql)
        if info_call is not None:
            self._handle_info_call(info_call, callback)
            return

        raw_query = _query_call(sql)
        if raw_query is not None:
            self._handle_raw_query(raw_query, callback)
            return

        cancel_target = _cancel_target(sql)
        if cancel_target is not None:
            self._handle_cancel(cancel_target, callback)
            return

        kill_target = _kill_target(sql)
        if kill_target is not None:
            self._handle_kill(kill_target, callback)
            return

        try:
            default_privileges = _default_privileges_call(sql)
        except CommandError as exc:
            self.server.record_error()
            callback(("ERROR", "42601", str(exc)), is_error=True)
            return

        if default_privileges is not None:
            self._handle_default_privileges(default_privileges, callback)
            return

        # Request for extra resources: SET mdp_memory_limit / threads.
        lowered = sql.lower()
        if "mdp_memory_limit" in lowered or "mdp_threads" in lowered:
            try:
                request = parse_resource_setting(sql)
            except ResourceLimitError as exc:
                self.server.record_error()
                callback(("ERROR", "22023", str(exc)), is_error=True)
                return

            if request is not None:
                self._handle_resource_request(request, callback)
                return

        # Session monitoring: mdp.sessions / mdp.session_metrics.
        if is_system_query(sql):
            try:
                table = self.server.system_query(sql, self.user)
            except RewriteError as exc:
                self.server.record_error()
                callback(("ERROR", exc.code, str(exc)), is_error=True)
                return
            except Exception as exc:
                self.server.record_error()
                code, message = _split_sqlstate(_first_line(exc))
                callback(("ERROR", code, message), is_error=True)
                return

            self.send_reader(self._arrow_reader(table), callback)
            return

        if _is_transaction_control(sql):
            # Transactions are no-ops, but pgJDBC/DBeaver require the
            # PostgreSQL command status (BEGIN/COMMIT/ROLLBACK), not SELECT 0.
            callback(_transaction_tag(sql), is_tag=True)
            return

        discard_tag = _discard_tag(sql)
        if discard_tag is not None:
            # Power BI/Npgsql sends DISCARD ALL during connection setup.
            # sqlglot parses the statement as an Alias, so handle it before
            # the host SQL rewrite.
            callback(discard_tag, is_tag=True)
            return

        deallocate_tag = _deallocate_tag(sql)
        if deallocate_tag is not None:
            # psycopg sends DEALLOCATE ALL while maintaining prepared
            # statements during rollback/reset.
            callback(deallocate_tag, is_tag=True)
            return

        try:
            query_args = kwargs.get("query_args")
            if query_args:
                sql = _bind_sql_params(sql, query_args)
            reader = self._reader(sql)
        except Exception as exc:
            fallback = catalog_fallback_table(sql)
            if fallback is not None:
                log.info("pg: catalog fallback: %s", exc)
                self.send_reader(self._arrow_reader(fallback), callback)
                return
            log.info("pg: query failed: %s", exc)
            self.server.record_error()
            # riffq accepts an error only through the callback with is_error=True;
            # an exception from handle_query breaks the connection worker.
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        if temp_effect is not None and temp_effect[0] == "create":
            self._temp_tables.add(temp_effect[1])
        self.send_reader(reader, callback)
