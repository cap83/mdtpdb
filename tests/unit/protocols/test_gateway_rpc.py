from types import SimpleNamespace

import pyarrow as pa
import pytest

from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.runtime.resources import ResourceRequest
from mdtpdb.protocols.control.gateway_rpc import (
    GatewayRpcServer,
    GatewayServerProxy,
)
from mdtpdb.sql.rewrite import RewriteError


class _FakeCatalog:
    def __init__(self):
        self.version = 1

    def current_version(self):
        return self.version


class _FakeServer:
    def __init__(self):
        self.catalog = _FakeCatalog()
        self.metadata_store = SimpleNamespace(version=1)
        self.queries = 0
        self.snapshots = 0
        self.metadata = Metadata(name="catalog")

    def authenticate(self, user, password):
        return user == "admin" and password == "secret"

    def apply_session_resources(self, session_id, user, request):
        assert isinstance(request, ResourceRequest)
        return {
            "session_id": session_id,
            "user": user,
            "threads": request.threads,
        }

    def submit_dml(self, sql, user, database, temp_tables):
        return SimpleNamespace(
            operation_id="op-1",
            spec=SimpleNamespace(kind="insert"),
            status="succeeded",
            rows_affected=2,
            error=None,
            error_code=None,
        )

    def system_query(self, sql, user):
        if sql == "bad":
            raise RewriteError("denied", "42501")
        return pa.table({"user": [user], "sql": [sql]})

    def snapshot(self):
        self.snapshots += 1
        return self.metadata

    def record_query(self):
        self.queries += 1

    def cancel_query(self, session_id, requester=None, notify=True):
        return {
            "session_id": session_id,
            "user_name": requester,
            "cancelled": True,
        }

    def set_session_setting(
        self, session_id, name, value, requester=None
    ):
        return {
            "name": name,
            "previous": "old",
            "value": value,
        }

    def get_session_setting(self, session_id, name, requester=None):
        return {"name": name, "value": "old"}


def _proxy(server):
    rpc = GatewayRpcServer(server, endpoint_count=2)
    config = SimpleNamespace(
        tls=SimpleNamespace(enabled=False),
        flight_port=8815,
    )
    proxy = GatewayServerProxy(rpc.endpoints, config)
    return rpc, proxy


def test_gateway_rpc_round_trips_control_operations():
    server = _FakeServer()
    rpc, proxy = _proxy(server)
    try:
        assert proxy.authenticate("admin", "secret") is True
        assert proxy.apply_session_resources(
            "session-1",
            "admin",
            ResourceRequest(memory_bytes=1024, threads=2),
        ) == {
            "session_id": "session-1",
            "user": "admin",
            "threads": 2,
        }
        assert proxy.set_session_setting(
            "session-1", "TimeZone", "UTC", requester="admin"
        ) == {
            "name": "TimeZone",
            "previous": "old",
            "value": "UTC",
        }
        assert proxy.get_session_setting(
            "session-1", "TimeZone", requester="admin"
        ) == {
            "name": "TimeZone",
            "value": "old",
        }
        job = proxy.submit_dml(
            "INSERT INTO t VALUES (1)",
            "admin",
            "main",
            temp_tables={"tmp"},
        )
        assert job.operation_id == "op-1"
        assert job.spec.kind == "insert"
        assert job.rows_affected == 2
        table = proxy.system_query("SELECT 1", "admin")
        assert table.to_pydict() == {
            "user": ["admin"],
            "sql": ["SELECT 1"],
        }
        proxy.record_query()
        assert server.queries == 1
    finally:
        proxy.close()
        rpc.close()


class _WaitServer(_FakeServer):
    def __init__(self):
        super().__init__()
        self.polls = 0

    def submit_dml(self, sql, user, database, temp_tables):
        return SimpleNamespace(
            operation_id="op-wait",
            spec=SimpleNamespace(kind="delete"),
            status="queued",
            rows_affected=None,
            error=None,
            error_code=None,
            wait_requested=True,
            wait_timeout=5.0,
        )

    def get_dml_job(self, operation_id):
        self.polls += 1
        if self.polls < 2:
            return {
                "status": "running",
                "rows_affected": None,
                "error": None,
                "error_code": None,
            }
        return {
            "status": "succeeded",
            "rows_affected": 7,
            "error": None,
            "error_code": None,
        }


def test_gateway_dml_wait_polls_without_blocking_submit_rpc():
    server = _WaitServer()
    rpc, proxy = _proxy(server)
    try:
        job = proxy.submit_dml(
            "DELETE FROM t WHERE id = 1",
            "admin",
            "main",
            temp_tables=set(),
        )
        assert job.status == "succeeded"
        assert job.rows_affected == 7
        assert server.polls >= 2
    finally:
        proxy.close()
        rpc.close()


def test_gateway_metadata_cache_uses_catalog_version():
    server = _FakeServer()
    rpc, proxy = _proxy(server)
    try:
        assert proxy.metadata.name == "catalog"
        assert server.snapshots == 1
        assert proxy.metadata.name == "catalog"
        assert server.snapshots == 1

        server.catalog.version = 2
        server.metadata = Metadata(name="catalog-v2")
        assert proxy.metadata.name == "catalog-v2"
        assert server.snapshots == 2
    finally:
        proxy.close()
        rpc.close()


def test_gateway_cancels_its_own_peer_session():
    server = _FakeServer()
    rpc, proxy = _proxy(server)
    try:
        connection = SimpleNamespace(
            _session_id="session-1",
            user="admin",
        )
        proxy.register_pg_connection("127.0.0.1", 12345, connection)
        assert proxy.cancel_pg_connection("127.0.0.1", 12345) is True
        proxy.unregister_pg_connection("127.0.0.1", 12345)
        assert proxy.cancel_pg_connection("127.0.0.1", 12345) is False
    finally:
        proxy.close()
        rpc.close()


def test_gateway_rpc_preserves_remote_errors():
    server = _FakeServer()
    rpc, proxy = _proxy(server)
    try:
        with pytest.raises(RewriteError) as exc:
            proxy.system_query("bad", "admin")
        assert exc.value.code == "42501"
    finally:
        proxy.close()
        rpc.close()
