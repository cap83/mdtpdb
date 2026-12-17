"""PostgreSQL backend connection and listener classes."""

from __future__ import annotations

import threading
from typing import Optional

import riffq

from mdtpdb.protocols.flight_client import MdtpFlightClient
from mdtpdb.protocols.pg.mixins.admin import AdminCommandMixin
from mdtpdb.protocols.pg.mixins.catalog import CatalogCommandMixin
from mdtpdb.protocols.pg.mixins.connection_lifecycle import ConnectionLifecycleMixin
from mdtpdb.protocols.pg.mixins.describe import DescribeCommandMixin
from mdtpdb.protocols.pg.mixins.info import InfoCommandMixin
from mdtpdb.protocols.pg.mixins.introspection import IntrospectionCommandMixin
from mdtpdb.protocols.pg.mixins.query import QueryCommandMixin
from mdtpdb.protocols.pg.mixins.roles import RoleCommandMixin
from mdtpdb.protocols.pg.mixins.session import SessionCommandMixin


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
