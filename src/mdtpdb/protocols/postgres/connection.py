# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL backend connection and listener classes."""

from __future__ import annotations

import threading
from typing import Optional

import riffq

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.protocols.postgres.handlers.admin import AdminCommandMixin
from mdtpdb.protocols.postgres.handlers.catalog import CatalogCommandMixin
from mdtpdb.protocols.postgres.handlers.connection_lifecycle import ConnectionLifecycleMixin
from mdtpdb.protocols.postgres.handlers.describe import DescribeCommandMixin
from mdtpdb.protocols.postgres.handlers.info import InfoCommandMixin
from mdtpdb.protocols.postgres.handlers.introspection import IntrospectionCommandMixin
from mdtpdb.protocols.postgres.handlers.query import QueryCommandMixin
from mdtpdb.protocols.postgres.handlers.roles import RoleCommandMixin
from mdtpdb.protocols.postgres.handlers.session import SessionCommandMixin
from mdtpdb.sql.admin import AdminSqlExecutor
from mdtpdb.sql.dispatcher import SqlCommandContext, SqlCommandDispatcher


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
        self._query_session_used = False
        self._active_sql: Optional[str] = None
        self._active_schema = None
        self._temp_tables: set[str] = set()
        self._sql_dispatcher = SqlCommandDispatcher(self.server)
        self._admin_sql = AdminSqlExecutor(self.server)

    def _sql_command_context(self) -> SqlCommandContext:
        return SqlCommandContext(
            user=self.user,
            database=self.database,
            session_id=self._session_id,
            temp_tables=self._temp_tables,
        )
