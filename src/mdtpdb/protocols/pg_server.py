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
import socket
import threading
from typing import Optional

import riffq

from mdtpdb.catalog.commands import (
    AlterDefaultPrivileges,
    CommandError,
    Drop,
    parse_command,
    parse_create_table_as,
)
from mdtpdb.core.sqltext import lookup_name
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError
from mdtpdb.core.logger import log
from mdtpdb.protocols.flight_client import MdtpFlightClient
from mdtpdb.protocols.pg_admin import AdminCommandMixin
from mdtpdb.protocols.pg_catalog import CatalogCommandMixin
from mdtpdb.protocols.pg_connection import ConnectionLifecycleMixin
from mdtpdb.protocols.pg_query import QueryCommandMixin
from mdtpdb.protocols.pg_describe import DescribeCommandMixin
from mdtpdb.protocols.pg_info import InfoCommandMixin, _info_call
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
from mdtpdb.protocols.pg_introspection import IntrospectionCommandMixin, _pg_type_oid, _view_column_rows
from mdtpdb.protocols.pg_roles import RoleCommandMixin, _role_command
from mdtpdb.protocols.pg_session import SessionCommandMixin, _is_plain_dml
from mdtpdb.protocols.pg_tls import PgTlsProxy

# Transaction control commands: a session holds no transactions, so
# we answer the client "ok" with an empty result and skip Flight.

# Settings that psql, DBeaver and the JDBC driver send when connecting. They
# make no sense for the DuckDB session, so they are answered with an empty
# result instead of being forwarded (DuckDB would reject unknown settings).
class MdtpPostgresConnection(ConnectionLifecycleMixin, QueryCommandMixin, DescribeCommandMixin, RoleCommandMixin, AdminCommandMixin, InfoCommandMixin, IntrospectionCommandMixin, CatalogCommandMixin, SessionCommandMixin, riffq.BaseConnection):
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
