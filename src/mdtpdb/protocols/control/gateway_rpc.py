# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator RPC surface for protocol gateway processes.

The PostgreSQL gateway runs in its own process. It keeps no catalog, DML queue
or session registry; every control operation goes through this JSON/Arrow RPC
to the coordinator and its services. The transport mirrors the catalog RPC
envelope and uses the shared process-neutral value codec.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from types import SimpleNamespace

import zmq

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.api.protocol import decode_request, encode_request
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.resources import ResourceLimitError, ResourceRequest
from mdtpdb.runtime.rpc_codec import decode_value, encode_value
from mdtpdb.sql.rewrite import RewriteError


class GatewayRpcError(RuntimeError):
    """The coordinator gateway RPC failed or was unavailable."""


class DmlJobInfo:
    """Small DML result object used by the PostgreSQL frontend."""

    def __init__(self, payload: dict) -> None:
        self.operation_id = str(payload.get("operation_id") or "")
        self.spec = SimpleNamespace(kind=str(payload.get("kind") or ""))
        self.status = str(payload.get("status") or "")
        self.rows_affected = payload.get("rows_affected")
        self.error = payload.get("error")
        self.error_code = payload.get("error_code")
        self.wait = bool(payload.get("wait", False))
        self.wait_timeout = payload.get("wait_timeout")


class GatewayRpcServer:
    """Serve coordinator operations to one or more gateway RPC endpoints."""

    def __init__(self, server, endpoint_count: int = 4) -> None:
        self._server = server
        self._context = zmq.Context()
        self._stop = threading.Event()
        self._sockets = []
        self._threads = []
        self.endpoints = []
        count = max(1, int(endpoint_count or 1))
        for index in range(count):
            socket = self._context.socket(zmq.REP)
            socket.setsockopt(zmq.LINGER, 0)
            socket.setsockopt(zmq.RCVTIMEO, 100)
            port = socket.bind_to_random_port("tcp://127.0.0.1")
            endpoint = f"tcp://127.0.0.1:{port}"
            self._sockets.append(socket)
            self.endpoints.append(endpoint)
            thread = threading.Thread(
                target=self._serve_socket,
                args=(socket,),
                name=f"mdtpdb-gateway-rpc-{index}",
                daemon=True,
            )
            self._threads.append(thread)
        for thread in self._threads:
            thread.start()

    def _serve_socket(self, socket) -> None:
        while not self._stop.is_set():
            try:
                raw = socket.recv()
            except zmq.Again:
                continue
            except Exception:
                break
            request = None
            try:
                request = decode_request(json.loads(raw.decode("utf-8")))
                if request.op != "gateway_call":
                    raise ValueError(f"unknown gateway RPC op: {request.op}")
                method = str(request.payload.get("method") or "")
                args = decode_value(request.payload.get("args") or [])
                kwargs = decode_value(request.payload.get("kwargs") or {})
                result = self._dispatch(method, args, kwargs)
                response = {
                    "protocol": 1,
                    "request_id": request.request_id,
                    "ok": True,
                    "result": encode_value(result),
                }
            except Exception as exc:
                response = {
                    "protocol": 1,
                    "request_id": (
                        request.request_id if request is not None else "unknown"
                    ),
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "error_code": getattr(exc, "code", None),
                }
            try:
                socket.send(json.dumps(response).encode("utf-8"))
            except Exception:
                break

    def _dispatch(self, method: str, args: list, kwargs: dict):
        if method == "catalog_call":
            name = str(args[0] if args else "")
            if name not in {
                "execute",
                "begin_promotion",
                "finish_promotion",
                "find_request",
                "claim_request",
                "record_request",
                "release_request",
                "import_duckdb",
                "get_ddl",
                "create_role",
                "drop_role",
                "drop_user",
                "grant_role",
                "revoke_role",
            }:
                raise ValueError(f"catalog method '{name}' is not remotely callable")
            call_args = args[1:]
            return getattr(self._server.catalog, name)(
                *call_args,
                **kwargs,
            )
        if method == "submit_dml":
            job = self._server.submit_dml(*args, **kwargs)
            if job is None:
                return None
            return {
                "operation_id": job.operation_id,
                "kind": job.spec.kind,
                "status": job.status,
                "rows_affected": job.rows_affected,
                "error": job.error,
                "error_code": job.error_code,
                "wait": bool(getattr(job, "wait_requested", False)),
                "wait_timeout": getattr(job, "wait_timeout", None),
            }
        if method == "get_dml_job":
            return self._server.get_dml_job(str(args[0]))
        if method == "metadata_version":
            current_version = getattr(
                self._server.catalog,
                "current_version",
                None,
            )
            if callable(current_version):
                return int(current_version())
            return int(self._server.metadata_store.version)
        if method == "dml_pending":
            return bool(self._server._dml_queue_pending())
        if method == "mirror_refresh":
            self._server.catalog_mutation_applied()
            return None
        if method == "merge_batch":
            admission = getattr(self._server, "admission", None)
            if admission is not None:
                admission.acquire()
            try:
                return self._server.compaction_merge_worker.merge_batch(
                    *args,
                    **kwargs,
                )
            finally:
                if admission is not None:
                    admission.release()
        if method == "execute_dml_job":
            return self._server.execute_queued_dml(args[0])
        if method == "execute_dml_batch":
            return self._server.execute_queued_dml_batch(args[0])
        if method == "cancel_dml_job":
            return self._server.cancel_dml_job(args[0])
        allowed = {
            "apply_session_resources",
            "authenticate",
            "backup_metadata",
            "begin_backup",
            "cancel_dml",
            "cancel_query",
            "change_password",
            "create_user",
            "drop_user",
            "export_session_parquet",
            "health",
            "is_read_only",
            "is_superuser",
            "promote_replica",
            "replication_status",
            "kill_session",
            "record_error",
            "record_query",
            "get_session_setting",
            "refresh_metadata",
            "reset_dml_wal",
            "set_session_setting",
            "use_session_database",
            "snapshot",
            "system_query",
            "user_must_change_password",
            "users_configured",
        }
        if method not in allowed:
            raise ValueError(f"gateway method '{method}' is not remotely callable")
        return getattr(self._server, method)(*args, **kwargs)

    def close(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=2)
        for socket in self._sockets:
            try:
                socket.close(linger=0)
            except Exception:
                pass
        try:
            self._context.term()
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class RpcClient:
    def __init__(self, endpoint: str, timeout_ms: int) -> None:
        self.endpoint = endpoint
        self.timeout_ms = int(timeout_ms)
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.REQ)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        self._socket.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        self._socket.connect(endpoint)

    def call(self, method: str, args: list, kwargs: dict):
        request = encode_request(
            "gateway_call",
            {
                "method": method,
                "args": [encode_value(item) for item in args],
                "kwargs": {
                    key: encode_value(value) for key, value in kwargs.items()
                },
            },
        )
        self._socket.send(json.dumps(request).encode("utf-8"))
        raw = self._socket.recv()
        payload = json.loads(raw.decode("utf-8"))
        if not payload.get("ok"):
            _raise_gateway_error(payload)
        return decode_value(payload.get("result"))

    def close(self) -> None:
        try:
            self._socket.close(linger=0)
        except Exception:
            pass
        try:
            self._context.term()
        except Exception:
            pass


class RpcClientPool:
    """Lease a few request/reply sockets for concurrent service calls."""

    def __init__(self, endpoints: list[str], timeout_ms: int = 600_000) -> None:
        if not endpoints:
            raise ValueError("RPC client pool requires at least one endpoint")
        self._clients = queue.Queue()
        for endpoint in endpoints:
            self._clients.put(RpcClient(endpoint, timeout_ms))

    def call(self, method: str, *args, **kwargs):
        client = self._clients.get()
        try:
            result = client.call(method, list(args), kwargs)
        except Exception:
            self._clients.put(client)
            raise
        self._clients.put(client)
        return result

    def close(self) -> None:
        while True:
            try:
                client = self._clients.get_nowait()
            except queue.Empty:
                break
            client.close()


def _raise_gateway_error(payload: dict):
    error_type = payload.get("error_type")
    message = str(payload.get("error") or "gateway RPC failed")
    code = payload.get("error_code")
    if error_type == "CatalogError":
        raise CatalogError(message)
    if error_type == "PermissionError":
        raise PermissionError(message)
    if error_type == "RewriteError":
        raise RewriteError(message, code or "XX000")
    if error_type == "ResourceLimitError":
        raise ResourceLimitError(message)
    if error_type == "ValueError":
        raise ValueError(message)
    if error_type == "TypeError":
        raise TypeError(message)
    if error_type == "LookupError":
        raise LookupError(message)
    raise GatewayRpcError(message)


class _RemoteCatalog:
    def __init__(self, gateway: "GatewayServerProxy") -> None:
        self._gateway = gateway

    def _call(self, method: str, *args, **kwargs):
        return self._gateway._call(
            "catalog_call",
            method,
            *args,
            **kwargs,
        )

    def execute(self, *args, **kwargs):
        return self._call("execute", *args, **kwargs)

    def begin_promotion(self, *args, **kwargs):
        return self._call("begin_promotion", *args, **kwargs)

    def finish_promotion(self, *args, **kwargs):
        return self._call("finish_promotion", *args, **kwargs)

    def find_request(self, *args, **kwargs):
        return self._call("find_request", *args, **kwargs)

    def claim_request(self, *args, **kwargs):
        return self._call("claim_request", *args, **kwargs)

    def record_request(self, *args, **kwargs):
        return self._call("record_request", *args, **kwargs)

    def release_request(self, *args, **kwargs):
        return self._call("release_request", *args, **kwargs)

    def import_duckdb(self, *args, **kwargs):
        return self._call("import_duckdb", *args, **kwargs)

    def get_ddl(self, *args, **kwargs):
        return self._call("get_ddl", *args, **kwargs)

    def create_role(self, *args, **kwargs):
        return self._call("create_role", *args, **kwargs)

    def drop_role(self, *args, **kwargs):
        return self._call("drop_role", *args, **kwargs)

    def drop_user(self, *args, **kwargs):
        return self._call("drop_user", *args, **kwargs)

    def grant_role(self, *args, **kwargs):
        return self._call("grant_role", *args, **kwargs)

    def revoke_role(self, *args, **kwargs):
        return self._call("revoke_role", *args, **kwargs)


class _RemoteMetadataStore:
    def __init__(self, gateway: "GatewayServerProxy") -> None:
        self._gateway = gateway

    @property
    def version(self) -> int:
        return int(self._gateway._call("metadata_version"))


class GatewayServerProxy:
    """Server-shaped facade used by the PostgreSQL gateway process."""

    def __init__(
        self,
        endpoints: list[str],
        config,
        *,
        timeout_ms: int = 600_000,
    ) -> None:
        self.config = config
        self.catalog = _RemoteCatalog(self)
        self.metadata_store = _RemoteMetadataStore(self)
        self._clients: queue.Queue = queue.Queue()
        self._metadata_lock = threading.RLock()
        self._metadata = None
        self._metadata_version = -1
        self._pg_connections: dict[tuple[str, int], object] = {}
        self._pg_connections_lock = threading.Lock()
        self._pg_client_peers: dict[int, tuple[str, int]] = {}
        for endpoint in endpoints:
            self._clients.put(RpcClient(endpoint, timeout_ms))

    def _call(self, method: str, *args, **kwargs):
        client = self._clients.get()
        try:
            result = client.call(method, list(args), kwargs)
        except (
            CatalogError,
            PermissionError,
            RewriteError,
            ResourceLimitError,
            ValueError,
            TypeError,
            LookupError,
        ):
            self._clients.put(client)
            raise
        except Exception:
            try:
                client.close()
            except Exception:
                pass
            try:
                replacement = RpcClient(
                    client.endpoint,
                    client.timeout_ms,
                )
            except Exception:
                replacement = None
            if replacement is not None:
                self._clients.put(replacement)
            raise
        self._clients.put(client)
        return result

    @property
    def flight_client_location(self) -> str:
        scheme = "grpc+tls" if self.config.tls.enabled else "grpc"
        return f"{scheme}://127.0.0.1:{self.config.flight_port}"

    @property
    def flight_tls_root_certs(self) -> bytes | None:
        if not self.config.tls.enabled:
            return None
        path = self.config.tls.ca_file or self.config.tls.cert_file
        return open(path, "rb").read()

    def _sync_metadata(self):
        with self._metadata_lock:
            version = int(self._call("metadata_version"))
            if self._metadata is None or version != self._metadata_version:
                self._metadata = self._call("snapshot")
                self._metadata_version = version
            return self._metadata

    @property
    def metadata(self):
        return self._sync_metadata()

    def snapshot(self):
        return self._sync_metadata()

    def refresh_metadata(self):
        result = self._call("refresh_metadata")
        with self._metadata_lock:
            self._metadata_version = -1
        return result

    def _rpc(self, name: str, *args, **kwargs):
        return self._call(name, *args, **kwargs)

    def authenticate(self, *args, **kwargs):
        return self._rpc("authenticate", *args, **kwargs)

    def users_configured(self):
        return self._rpc("users_configured")

    def is_read_only(self):
        return self._rpc("is_read_only")

    def replication_status(self):
        return self._rpc("replication_status")

    def promote_replica(self, *args, **kwargs):
        return self._rpc("promote_replica", *args, **kwargs)

    def is_superuser(self, *args, **kwargs):
        return self._rpc("is_superuser", *args, **kwargs)

    def user_must_change_password(self, *args, **kwargs):
        return self._rpc("user_must_change_password", *args, **kwargs)

    def create_user(self, *args, **kwargs):
        return self._rpc("create_user", *args, **kwargs)

    def drop_user(self, *args, **kwargs):
        return self._rpc("drop_user", *args, **kwargs)

    def change_password(self, *args, **kwargs):
        return self._rpc("change_password", *args, **kwargs)

    def apply_session_resources(self, *args, **kwargs):
        return self._rpc("apply_session_resources", *args, **kwargs)

    def set_session_setting(self, *args, **kwargs):
        return self._rpc("set_session_setting", *args, **kwargs)

    def get_session_setting(self, *args, **kwargs):
        return self._rpc("get_session_setting", *args, **kwargs)

    def use_session_database(self, *args, **kwargs):
        return self._rpc("use_session_database", *args, **kwargs)

    def backup_metadata(self, *args, **kwargs):
        return self._rpc("backup_metadata", *args, **kwargs)

    def begin_backup(self, *args, **kwargs):
        return self._rpc("begin_backup", *args, **kwargs)

    def cancel_dml(self, *args, **kwargs):
        return self._rpc("cancel_dml", *args, **kwargs)

    def cancel_query(self, *args, **kwargs):
        return self._rpc("cancel_query", *args, **kwargs)

    def kill_session(self, *args, **kwargs):
        return self._rpc("kill_session", *args, **kwargs)

    def export_session_parquet(self, *args, **kwargs):
        return self._rpc("export_session_parquet", *args, **kwargs)

    def health(self):
        return self._rpc("health")

    def record_query(self):
        return self._rpc("record_query")

    def record_error(self):
        return self._rpc("record_error")

    def reset_dml_wal(self, *args, **kwargs):
        return self._rpc("reset_dml_wal", *args, **kwargs)

    def system_query(self, *args, **kwargs):
        return self._rpc("system_query", *args, **kwargs)

    def submit_dml(self, *args, **kwargs):
        result = self._rpc("submit_dml", *args, **kwargs)
        if result is None:
            return None
        job = DmlJobInfo(result)
        if job.wait:
            self._wait_dml(job)
        return job

    def _wait_dml(self, job: DmlJobInfo) -> None:
        """Wait by polling so a long job never occupies a blocking RPC."""
        timeout = job.wait_timeout
        deadline = (
            None
            if timeout is None
            else time.monotonic() + float(timeout)
        )
        while True:
            state = self._rpc("get_dml_job", job.operation_id)
            if state:
                job.status = str(state.get("status") or job.status)
                job.rows_affected = state.get("rows_affected")
                job.error = state.get("error")
                job.error_code = state.get("error_code")
                if job.status not in ("queued", "running"):
                    if job.status != "succeeded":
                        raise RewriteError(
                            job.error or "DML job failed",
                            job.error_code or "XX000",
                        )
                    return
            if deadline is not None and time.monotonic() >= deadline:
                raise RewriteError(
                    f"DML wait timeout after {timeout:g}s",
                    "57014",
                )
            time.sleep(0.25)

    def register_pg_connection(self, ip: str, port: int, connection) -> None:
        with self._pg_connections_lock:
            self._pg_connections[(str(ip), int(port))] = connection

    def register_pg_client(
        self,
        backend_port: int,
        client_ip: str,
        client_port: int,
    ) -> None:
        with self._pg_connections_lock:
            self._pg_client_peers[int(backend_port)] = (
                str(client_ip),
                int(client_port),
            )

    def pg_client_peer(self, backend_port: int) -> tuple[str, int] | None:
        with self._pg_connections_lock:
            return self._pg_client_peers.get(int(backend_port))

    def unregister_pg_client(self, backend_port: int) -> None:
        with self._pg_connections_lock:
            self._pg_client_peers.pop(int(backend_port), None)

    def unregister_pg_connection(self, ip: str, port: int) -> None:
        with self._pg_connections_lock:
            self._pg_connections.pop((str(ip), int(port)), None)

    def cancel_pg_connection(self, ip: str, port: int) -> bool:
        """Cancel the session query owning a gateway-local peer."""
        with self._pg_connections_lock:
            connection = self._pg_connections.get((str(ip), int(port)))
        if connection is None:
            return False
        session_id = getattr(connection, "_session_id", None)
        if not session_id:
            return False
        try:
            self.cancel_query(session_id, getattr(connection, "user", None))
            return True
        except Exception:
            log.exception("pg gateway: cancel by peer failed")
            return False

    def close(self) -> None:
        while True:
            try:
                client = self._clients.get_nowait()
            except queue.Empty:
                break
            client.close()
