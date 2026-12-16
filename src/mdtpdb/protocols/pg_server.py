"""
Postgres wire frontend.

Users connect with an ordinary PG client (psql, psycopg, BI) and send SQL
in the DuckDB dialect. The PG connection does not execute SQL itself: on the
first query it logs in to the local Arrow Flight server — gets a session
(a separate process with its own DuckDB) — and then proxies queries there,
returning the result as an Arrow stream.

This scheme is the first step: the PG frontend stays thin, and all data
work goes through a single channel (Flight). When SQL rewriting by the
catalog and permission checks appear, the PG layer will not notice.
"""

import os
import re
import socket
import threading
from typing import Callable, Optional

import pyarrow as pa
import riffq

from mdtpdb.catalog.commands import (
    AlterDefaultPrivileges,
    CommandError,
    Drop,
    parse_command,
    parse_create_table_as,
)
from mdtpdb.core.password_policy import before_password_change_allowed
from mdtpdb.core.dml_queue import parse_dml
from mdtpdb.core.sqltext import lookup_name
from mdtpdb.core.pg_settings import settings_query
from mdtpdb.core.resources import ResourceLimitError, parse_resource_setting
from mdtpdb.core.sessions_view import is_system_query
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError
from mdtpdb.core.logger import log
from mdtpdb.protocols.flight_client import MdtpFlightClient
from mdtpdb.protocols.pg_admin import AdminCommandMixin
from mdtpdb.protocols.pg_catalog import CatalogCommandMixin
from mdtpdb.protocols.pg_connection import ConnectionLifecycleMixin
from mdtpdb.protocols.pg_info import InfoCommandMixin, _info_call, _pg_database_only_query
from mdtpdb.protocols.pg_parsing import (
    _CLIENT_SETTINGS,
    _CURRENT_SCHEMA,
    _CANCEL_QUERY,
    _KILL_QUERY,
    _KILL_CALL,
    _INFO_FUNCTIONS,
    _is_comment_only,
    _CATALOG_SCHEMAS,
    _KNOWN_CATALOG_RELATIONS,
    _CATALOG_INT_COLUMNS,
    _CATALOG_BOOL_COLUMNS,
    _catalog_only_expression,
    catalog_fallback_table,
    unknown_catalog_relation,
    _cancel_target,
    _kill_target,
    _DEFAULT_PRIVILEGES_CALL,
    _QUERY_CALL,
    _query_call,
    _IMPORT_CALL,
    _import_call,
    _BACKUP_METADATA_CALL,
    _backup_metadata_call,
    _default_privileges_call,
    _is_client_setting,
    _SHOW_SETTING,
    _SHOW_VALUES,
    _show_setting,
    _temp_table_ddl,
    _transaction_tag,
    _DML_WAL_RESET_CALL,
    _dml_wal_reset_call,
    _sql_literal,
    _bind_sql_params,
    DML_RESULT_SCHEMA,
    _dml_result_table,
    _empty_dml_result,
)
from mdtpdb.protocols.pg_introspection import IntrospectionCommandMixin, _pg_type_oid, _type_info_oid, _view_column_rows, _viewdef_call
from mdtpdb.protocols.pg_roles import RoleCommandMixin, _role_command, _user_command
from mdtpdb.protocols.pg_session import SessionCommandMixin, _is_plain_dml, _is_transaction_control
from mdtpdb.protocols.pg_text import empty_reader as _empty_reader
from mdtpdb.protocols.pg_text import first_line as _first_line
from mdtpdb.protocols.pg_text import redact_sql as _redact_sql
from mdtpdb.protocols.pg_text import split_sqlstate as _split_sqlstate
from mdtpdb.protocols.pg_text import strip_sql_comments as _strip_sql_comments
from mdtpdb.protocols.pg_tls import PgTlsProxy

# Transaction control commands: a session holds no transactions, so
# we answer the client "ok" with an empty result and skip Flight.

# Settings that psql, DBeaver and the JDBC driver send when connecting. They
# make no sense for the DuckDB session, so they are answered with an empty
# result instead of being forwarded (DuckDB would reject unknown settings).
class MdtpPostgresConnection(ConnectionLifecycleMixin, RoleCommandMixin, AdminCommandMixin, InfoCommandMixin, IntrospectionCommandMixin, CatalogCommandMixin, SessionCommandMixin, riffq.BaseConnection):
    """One client PG connection = one Flight session."""

    server = None  # injected by the MdtpPostgresServer factory

    def __init__(self, conn_id: int, executor) -> None:
        super().__init__(conn_id, executor)
        self.user: Optional[str] = None
        self.password: Optional[str] = None
        self.database: Optional[str] = None
        self.client_addr: Optional[str] = None
        self._session_id: Optional[str] = None
        self._client: Optional[MdtpFlightClient] = None
        self.client_metadata: dict = {}
        self._lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_reader = None
        self._session_query_active = False
        self._active_sql: Optional[str] = None
        self._active_schema = None
        self._temp_tables: set[str] = set()

    # --- lifecycle --------------------------------------------------------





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
            self._handle_describe(sql, callback)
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

        try:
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



    def _handle_describe(
        self,
        sql: str,
        callback: Callable[..., None],
        depth: int = 0,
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
            self.send_reader(_empty_reader(), callback)
            return

        # Leading comments are common in DBeaver scripts. Classify the
        # statement by its first real keyword, not by "--" / "/*".
        text = _strip_sql_comments(sql).strip().rstrip(";").strip()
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
            self.send_reader(_empty_reader(), callback)
            return

        info_call = _info_call(sql)
        if info_call is not None:
            try:
                table = self._info_table(*info_call)
            except Exception as exc:
                self.server.record_error()
                code, message = _split_sqlstate(_first_line(exc))
                callback(("ERROR", code, message), is_error=True)
                return
            self.send_reader(self._arrow_reader(table), callback)
            return

        # A prepared SELECT mdp_query(...) describes the inner query.
        raw_query = _query_call(sql)
        if raw_query is not None:
            if depth >= 2:
                self.send_reader(_empty_reader(), callback)
                return
            self._handle_describe(raw_query, callback, depth + 1)
            return

        try:
            if _cancel_target(sql) is not None or _is_client_setting(sql):
                self.send_reader(_empty_reader(), callback)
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
                table = self._execute(
                    "select * from (\n"
                    f"{text}\n"
                    ") as _mdp_describe limit 0"
                )
            elif first in ("show", "describe", "explain", "summarize"):
                table = self._execute(text)
            else:
                # CREATE/DROP/INSERT/UPDATE/DELETE/SET/... have no result
                # columns; the real execution happens in the second call.
                self.send_reader(_empty_reader(), callback)
                return
        except Exception as exc:
            fallback = catalog_fallback_table(sql)
            if fallback is not None:
                log.info("pg: catalog fallback (describe): %s", exc)
                self.send_reader(self._arrow_reader(fallback), callback)
                return
            log.info("pg: describe failed: %s", exc)
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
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




    # --- internals --------------------------------------------------------












































class _PgCatalogSource:
    """Live metadata source for the riffq pg_catalog/information_schema.

    One instance is created per user by riffq's per-connection catalog context.
    Without a user the source remains the bootstrap/open variant.
    """

    def __init__(self, server, user: str | None = None) -> None:
        self.server = server
        self.user = user

    def for_user(self, user: str) -> "_PgCatalogSource":
        return _PgCatalogSource(self.server, user)

    def _allowed(self, metadata, database, schema, relation) -> bool:
        if not self.user:
            return True
        try:
            PermissionChecker(metadata, self.user).check(
                ("SELECT", "INSERT", "CREATE", "DELETE", "ALL"),
                database,
                schema,
                relation,
            )
        except RewriteError:
            return False
        return True

    def databases(self, callback) -> None:
        metadata = self.server.snapshot()
        callback(
            [
                {
                    "oid": database.oid,
                    "name": database.name,
                    "datdba": database.owner_oid,
                }
                for database in (metadata.databases.values() if metadata else [])
            ]
        )

    def schemas(self, database, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        callback(
            [
                {
                    "oid": schema.oid,
                    "name": schema.name,
                    "owner_oid": schema.owner_oid,
                }
                for schema in (db.schemas.values() if db else [])
            ]
        )

    def relations(self, database, schema, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        schema_obj = lookup_name(db.schemas, schema) if db else None

        tables = [
            table
            for table in (schema_obj.tables.values() if schema_obj else [])
            if db is not None
            and schema_obj is not None
            and self._allowed(metadata, db, schema_obj, table)
        ]
        views = [
            view
            for view in (schema_obj.views.values() if schema_obj else [])
            if db is not None
            and schema_obj is not None
            and self._allowed(metadata, db, schema_obj, view)
        ]

        rows = [
            {
                "oid": table.oid,
                "reltype_oid": table.oid + 1_000_000,
                "name": table.name,
                "kind": "table",
                "owner_oid": table.owner_oid,
                "has_index": False,
            }
            for table in tables
        ]

        rows.extend(
            {
                "oid": view.oid,
                "reltype_oid": view.oid + 1_000_000,
                "name": view.name,
                "kind": "view",
                "owner_oid": view.owner_oid,
                "has_index": False,
            }
            for view in views
        )

        callback(rows)

    def columns(self, database, schema, relation, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        schema_obj = lookup_name(db.schemas, schema) if db else None
        table = lookup_name(schema_obj.tables, relation) if schema_obj else None
        view = lookup_name(schema_obj.views, relation) if schema_obj else None

        if table is not None and not self._allowed(
            metadata, db, schema_obj, table
        ):
            table = None
        if view is not None and not self._allowed(
            metadata, db, schema_obj, view
        ):
            view = None

        if table is not None:
            columns = [
                (column.name, column.data_type, bool(column.nullable))
                for column in table.columns
            ]
        elif view is not None:
            columns = _view_column_rows(
                metadata, db.name, schema_obj.name, view
            )
        else:
            columns = []

        callback(
            [
                {
                    "name": name,
                    "type_oid": _pg_type_oid(data_type),
                    "nullable": nullable,
                }
                for name, data_type, nullable in columns
            ]
        )


def _free_loopback_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


class MdtpPostgresServer:
    """PG listener on top of riffq."""

    def __init__(self, server, host: str, port: int) -> None:
        self.server = server
        self.address = f"{host}:{port}"
        self._tls_proxy = None
        self._serve_thread = None

        connection_cls = type(
            "BoundMdtpPostgresConnection",
            (MdtpPostgresConnection,),
            {"server": server},
        )

        if server.config.tls.enabled:
            backend_port = _free_loopback_port()
            backend_address = f"127.0.0.1:{backend_port}"
            self._server = riffq.RiffqServer(backend_address, connection_cls)
            self._tls_proxy = PgTlsProxy(
                host,
                port,
                "127.0.0.1",
                backend_port,
                server.config.tls.cert_file,
                server.config.tls.key_file,
                on_cancel=self._cancel_by_peer,
            )
        else:
            self._server = riffq.RiffqServer(self.address, connection_cls)

        # psql/BI clients read pg_catalog and information_schema, we serve them
        # from the live catalog rather than from the session DuckDB.
        self._server.set_lazy_catalog(_PgCatalogSource(server))

        # The forked riffq sends non-catalog user SQL straight to the host,
        # bypassing DataFusion parser/planner limitations (CTE joins, ASOF,
        # trailing comments, ...). Docker already enables it; default it on
        # for local/Windows starts too. Set MDTPDB_RIFFQ_PASSTHROUGH=0 to opt
        # out. The official wheel has no setter, so warn and continue.
        raw_passthrough = os.environ.get("MDTPDB_RIFFQ_PASSTHROUGH", "1")
        if raw_passthrough.lower() not in {"0", "false", "no", "off"}:
            setter = getattr(self._server, "set_query_passthrough", None)
            if setter is None:
                log.warning(
                    "pg: MDTPDB_RIFFQ_PASSTHROUGH is set but riffq has no "
                    "passthrough support"
                )
            else:
                setter(True)
                log.info("pg: riffq query passthrough enabled")

    def _cancel_by_peer(self, ip: str, port: int) -> bool:
        resolver = getattr(self.server, "cancel_pg_connection", None)
        if resolver is None:
            return False
        return bool(resolver(ip, port))

    def _serve_backend(self) -> None:
        try:
            self._server.start(tls=False, catalog_emulation=True)
        except Exception:
            log.exception("pg: backend listener stopped unexpectedly")

    def serve(self) -> None:
        if self._tls_proxy is not None:
            log.info("pg: TLS-only listener on %s", self.address)
            self._serve_thread = threading.Thread(
                target=self._serve_backend,
                name="mdtpdb-pg-backend",
                daemon=True,
            )
            self._serve_thread.start()
            self._tls_proxy.serve_forever()
            return

        log.info("pg: listening on %s", self.address)
        self._server.start(tls=False, catalog_emulation=True)

    def stop(self) -> None:
        if self._tls_proxy is not None:
            self._tls_proxy.stop()
