# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL SQL compatibility frontend.

This module owns PG-specific SQL compatibility and classification. Core
catalog/CTAS/DML execution is delegated to the protocol-neutral
:class:`mdtpdb.sql.dispatcher.SqlCommandDispatcher`.
"""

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
from mdtpdb.sql.admin import (
    AdminSqlCall,
    parse_admin_call,
    parse_use_database,
)
from mdtpdb.sql.rewrite import RewriteError


def handle_pg_query(
    connection,
    sql: str,
    callback: Callable[..., None] = lambda *a, **k: None,
    **kwargs,
) -> None:
    log.info("pg: query user=%s sql=%s", connection.user, _redact_sql(sql.strip()))
    connection.server.record_query()
    temp_effect = (
        None if kwargs.get("do_describe") else _temp_table_ddl(sql)
    )

    viewdef = _viewdef_call(sql)
    if viewdef is not None:
        connection._handle_viewdef(viewdef, callback)
        return

    type_oid = _type_info_oid(sql, kwargs.get("query_args"))
    if type_oid is not None:
        connection._handle_type_info(type_oid, callback)
        return

    user_command = _user_command(sql)
    if user_command is not None:
        if kwargs.get("do_describe"):
            connection.send_reader(_empty_reader(), callback)
            return
        connection._handle_user_command(user_command, callback)
        return

    if (
        connection.server.user_must_change_password(connection.user)
        and not before_password_change_allowed(sql)
    ):
        connection.server.record_error()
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

    try:
        use_database = parse_use_database(sql)
    except RewriteError as exc:
        connection.server.record_error()
        callback(("ERROR", exc.code, str(exc)), is_error=True)
        return
    if use_database is not None:
        if kwargs.get("do_describe"):
            connection.send_reader(_empty_reader(), callback)
            return
        connection._handle_use_database(use_database, callback)
        return

    role_command = _role_command(sql)
    if role_command is not None:
        if kwargs.get("do_describe"):
            connection.send_reader(
                connection._arrow_reader(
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
        connection._handle_role_command(role_command, callback)
        return

    # DBeaver may send a trailing `-- comment` as its own extended-protocol
    # statement. PostgreSQL treats that as an empty query, not as a syntax
    # error, so answer with an empty result.
    if _is_comment_only(sql):
        connection.send_reader(_empty_reader(), callback)
        return

    if _pg_database_only_query(sql):
        connection._handle_pg_database(sql, callback)
        return

    settings = settings_query(sql)
    if settings is not None:
        if kwargs.get("do_describe"):
            settings = settings.slice(0, 0)
        connection.send_reader(connection._arrow_reader(settings), callback)
        return

    if unknown_catalog_relation(sql):
        stub = catalog_fallback_table(sql)
        if stub is not None:
            log.info("pg: unknown catalog relation stub")
            connection.send_reader(connection._arrow_reader(stub), callback)
            return

    # Prepared statements call the handler twice: first to describe the
    # result (do_describe=True), then to execute. The describe phase must
    # not run DDL/DML or other side-effecting statements.
    backup_path = _backup_metadata_call(sql)
    if backup_path is not None:
        if kwargs.get("do_describe"):
            empty = connection._admin_sql.empty_table(
                AdminSqlCall(
                    "mdp_backup_metadata",
                    {"path": backup_path},
                )
            )
            connection.send_reader(
                connection._arrow_reader(empty),
                callback,
            )
            return
        connection._handle_backup_metadata(backup_path, callback)
        return

    import_call = _import_call(sql)
    if import_call is not None:
        if kwargs.get("do_describe"):
            # Prepared clients need the result shape, but must not run the
            # import during Describe.
            empty = connection._admin_sql.empty_table(
                AdminSqlCall(
                    "mdp_import_duckdb",
                    {"path": import_call[0], "name": import_call[1]},
                )
            )
            connection.send_reader(
                connection._arrow_reader(empty),
                callback,
            )
            return
        connection._handle_import_duckdb(*import_call, callback)
        return

    admin_call = parse_admin_call(sql)
    if admin_call is not None and admin_call.name in {
        "mdp_set_setting",
        "mdp_get_setting",
        "mdp_get_ddl",
    }:
        if kwargs.get("do_describe"):
            empty = connection._admin_sql.empty_table(admin_call)
            connection.send_reader(
                connection._arrow_reader(empty),
                callback,
            )
            return
        try:
            connection._cancel_active_reader()
            connection._login()
            table = connection._admin_sql.execute_call(
                admin_call,
                user=connection.user,
                session_id=connection._session_id,
                database=connection.database,
            )
        except LookupError as exc:
            connection.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
            return
        except RewriteError as exc:
            connection.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            connection.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return
        connection.send_reader(
            connection._arrow_reader(table),
            callback,
        )
        return

    if kwargs.get("do_describe"):
        connection._handle_describe(
            sql, callback, query_args=kwargs.get("query_args")
        )
        return

    reset_confirm = _dml_wal_reset_call(sql)
    if reset_confirm is not None:
        try:
            table = connection._admin_sql.execute_call(
                AdminSqlCall(
                    "mdp_dml_wal_reset",
                    {"confirm": reset_confirm},
                ),
                user=connection.user,
                session_id=connection._session_id,
            )
        except RewriteError as exc:
            connection.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            connection.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return
        connection.send_reader(connection._arrow_reader(table), callback)
        return

    if (
        temp_effect is not None
        and temp_effect[0] == "drop"
        and temp_effect[1] in connection._temp_tables
    ):
        connection._handle_temp_drop(sql, temp_effect[1], callback)
        return

    try:
        command = parse_command(sql)
    except CommandError as exc:
        connection.server.record_error()
        callback(("ERROR", "42601", str(exc)), is_error=True)
        return

    # Catalog commands run in the parent process: it owns the
    # catalog and publishes a new snapshot after a change.
    if command is not None:
        connection._handle_catalog(command, callback, sql=sql)
        return

    # `CREATE TABLE ... AS SELECT` promotes a session result (often a
    # temporary table) into a permanent catalog table.
    create_as = parse_create_table_as(sql)
    if create_as is not None:
        connection._handle_create_table_as(create_as, callback)
        return

    try:
        dml_sql = _bind_sql_params(sql, kwargs.get("query_args"))
        dml_job = connection._sql_dispatcher.submit_dml(
            dml_sql,
            connection._sql_command_context(),
        )
    except RewriteError as exc:
        connection.server.record_error()
        callback(("ERROR", exc.code, str(exc)), is_error=True)
        return
    if dml_job is not None:
        connection.send_reader(
            connection._arrow_reader(_dml_result_table(dml_job)), callback
        )
        return

    if _is_client_setting(sql):
        connection.send_reader(_empty_reader(), callback)
        return

    # riffq answers current_schema() with pg_catalog; DBeaver uses it to
    # pick the initial schema, so report the session default instead.
    if _CURRENT_SCHEMA.match(sql):
        table = pa.table({"current_schema": ["public"]})
        connection.send_reader(connection._arrow_reader(table), callback)
        return

    show_setting = _show_setting(sql)
    if show_setting is not None:
        column, value = show_setting
        connection.send_reader(
            connection._arrow_reader(pa.table({column: [value]})),
            callback,
        )
        return

    info_call = _info_call(sql)
    if info_call is not None:
        connection._handle_info_call(info_call, callback)
        return

    raw_query = _query_call(sql)
    if raw_query is not None:
        connection._handle_raw_query(raw_query, callback)
        return

    cancel_target = _cancel_target(sql)
    if cancel_target is not None:
        connection._handle_cancel(cancel_target, callback)
        return

    kill_target = _kill_target(sql)
    if kill_target is not None:
        connection._handle_kill(kill_target, callback)
        return

    try:
        default_privileges = _default_privileges_call(sql)
    except CommandError as exc:
        connection.server.record_error()
        callback(("ERROR", "42601", str(exc)), is_error=True)
        return

    if default_privileges is not None:
        connection._handle_default_privileges(default_privileges, callback)
        return

    # Request for extra resources: SET mdp_memory_limit / threads.
    lowered = sql.lower()
    if "mdp_memory_limit" in lowered or "mdp_threads" in lowered:
        try:
            request = parse_resource_setting(sql)
        except ResourceLimitError as exc:
            connection.server.record_error()
            callback(("ERROR", "22023", str(exc)), is_error=True)
            return

        if request is not None:
            connection._handle_resource_request(request, callback)
            return

    # Session monitoring: mdp.sessions / mdp.session_metrics.
    if is_system_query(sql):
        try:
            table = connection.server.system_query(sql, connection.user)
        except RewriteError as exc:
            connection.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            connection.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        connection.send_reader(connection._arrow_reader(table), callback)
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
        reader = connection._reader(sql)
    except Exception as exc:
        fallback = catalog_fallback_table(sql)
        if fallback is not None:
            log.info("pg: catalog fallback: %s", exc)
            connection.send_reader(connection._arrow_reader(fallback), callback)
            return
        log.info("pg: query failed: %s", exc)
        connection.server.record_error()
        # riffq accepts an error only through the callback with is_error=True;
        # an exception from handle_query breaks the connection worker.
        code, message = _split_sqlstate(_first_line(exc))
        callback(("ERROR", code, message), is_error=True)
        return

    if temp_effect is not None and temp_effect[0] == "create":
        connection._temp_tables.add(temp_effect[1])
    connection.send_reader(reader, callback)
