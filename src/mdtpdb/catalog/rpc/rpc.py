# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Request/reply transport for an out-of-process catalog service.

The wire payload is JSON with explicit markers for filesystem paths, typed
catalog commands and Arrow tables. It does not use pickle. The proxy exposes
the same method surface as the local catalog facade, so coordinator code can
move to the remote implementation without changing call sites.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager

import zmq

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.api.protocol import decode_request, encode_request
from mdtpdb.runtime.rpc_codec import decode_value as _decode_value
from mdtpdb.runtime.rpc_codec import encode_value as _encode_value


class CatalogRpcError(RuntimeError):
    """The catalog RPC request failed or the service is unavailable."""


_READ_COMMAND_TYPES = {
    "ShowDatabases",
    "ShowSchemas",
    "ShowTables",
}

_MUTATING_METHODS = {
    "create_user",
    "change_password",
    "bootstrap",
    "execute",
    "import_duckdb",
    "create_role",
    "drop_role",
    "drop_user",
    "grant_role",
    "revoke_role",
    "begin_promotion",
    "finish_promotion",
    "ingest",
    "commit_ingest",
    "commit_partitioned_ingest",
    "replace_table_files",
    "apply_compaction",
    "replace_partition_files",
    "apply_partition_compaction",
    "prune_expired_partitions",
    "apply_replication_changeset",
}


def _raise_remote_error(
    error_type: str,
    message: str,
    code: str | None = None,
) -> None:
    if error_type == "CatalogError":
        raise CatalogError(message)
    if error_type == "PermissionError":
        raise PermissionError(message)
    if error_type == "RewriteError":
        from mdtpdb.sql.rewrite import RewriteError

        raise RewriteError(message, code or "XX000")
    if error_type == "ValueError":
        raise ValueError(message)
    if error_type == "TypeError":
        raise TypeError(message)
    raise CatalogRpcError(message)


class CatalogRpcServiceProxy:
    """Client-side proxy with the same method surface as ``CatalogService``."""

    def __init__(
        self,
        endpoint: str,
        *,
        timeout_ms: int = 120_000,
        on_mutation=None,
    ) -> None:
        self.endpoint = endpoint
        self.timeout_ms = timeout_ms
        self._on_mutation = on_mutation
        self._closed = False
        self._context = None
        self._socket = None
        self._lock = threading.RLock()
        self._write_lock = threading.RLock()
        self._open()

    def _open(self):
        if self._closed:
            raise CatalogRpcError("catalog client is closed")
        self._context = zmq.Context()
        socket = self._zmq_socket()
        socket.connect(self.endpoint)
        self._socket = socket

    def _reset(self):
        socket = self._socket
        self._socket = None
        if socket is not None:
            try:
                socket.close(linger=0)
            except Exception:
                pass
        context = self._context
        self._context = None
        if context is not None:
            try:
                context.term()
            except Exception:
                pass

    def _zmq_socket(self):
        socket = self._context.socket(zmq.REQ)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        socket.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        return socket

    def _call(self, method: str, *args, notify: bool = True, **kwargs):
        request = encode_request(
            "catalog_call",
            {
                "method": method,
                "args": [_encode_value(item) for item in args],
                "kwargs": {
                    key: _encode_value(value)
                    for key, value in kwargs.items()
                },
            },
        )
        with self._lock:
            if self._socket is None:
                self._open()
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self._reset()
                raise CatalogRpcError("catalog service timeout") from exc
            except Exception as exc:
                self._reset()
                raise CatalogRpcError(
                    f"catalog service request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                _raise_remote_error(
                    str(payload.get("error_type") or ""),
                    str(payload.get("error") or "catalog service error"),
                    payload.get("error_code"),
                )
            result = _decode_value(payload.get("result"))
            mutating = method in _MUTATING_METHODS
            if (
                method == "execute"
                and args
                and type(args[0]).__name__ in _READ_COMMAND_TYPES
            ):
                mutating = False
            if notify and self._on_mutation is not None and mutating:
                self._on_mutation()
            return result

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*args, **kwargs):
            return self._call(name, *args, **kwargs)

        return call

    def write_lock(self):
        # The catalog process has its own lock. This local lock serializes
        # coordinator-side mirror updates and readers of the mirror.
        return self._write_lock

    def acquire_partition_lease(self, *args, **kwargs):
        return self._call("acquire_partition_lease", *args, notify=False, **kwargs)

    def release_partition_lease(self, token):
        return self._call("release_partition_lease", token, notify=False)

    @contextmanager
    def partition_lease(self, *args, **kwargs):
        token = self.acquire_partition_lease(*args, **kwargs)
        try:
            yield token
        finally:
            self.release_partition_lease(token)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._reset()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class CatalogRpcServer:
    """Serve one CatalogService over a REP socket."""

    def __init__(self, service, *, bind_endpoint: str = "tcp://127.0.0.1:*") -> None:
        self._service = service
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.REP)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.setsockopt(zmq.RCVTIMEO, 200)
        self._stop = threading.Event()
        if bind_endpoint.endswith(":*"):
            host = bind_endpoint[:-2]
            port = self._socket.bind_to_random_port(host)
            self.endpoint = f"{host}:{port}"
        else:
            self._socket.bind(bind_endpoint)
            self.endpoint = bind_endpoint

    def serve_forever(self) -> None:
        while not self._stop.is_set():
            try:
                raw = self._socket.recv()
            except zmq.Again:
                continue
            except Exception:
                break
            request = None
            try:
                request = decode_request(json.loads(raw.decode("utf-8")))
                if request.op == "catalog_stop":
                    self._socket.send(
                        json.dumps(
                            {
                                "protocol": 1,
                                "request_id": request.request_id,
                                "ok": True,
                            }
                        ).encode("utf-8")
                    )
                    break
                if request.op != "catalog_call":
                    raise ValueError(f"unknown catalog RPC op: {request.op}")
                method = request.payload.get("method")
                if not isinstance(method, str) or not method:
                    raise ValueError("catalog RPC method is required")
                if method.startswith("_") or method in (
                    "write_lock",
                    "partition_lease",
                ):
                    raise ValueError(f"method '{method}' is not remotely callable")
                args = _decode_value(request.payload.get("args") or [])
                kwargs = _decode_value(request.payload.get("kwargs") or {})
                result = getattr(self._service, method)(*args, **kwargs)
                response = {
                    "protocol": 1,
                    "request_id": request.request_id,
                    "ok": True,
                    "result": _encode_value(result),
                }
            except Exception as exc:
                response = {
                    "protocol": 1,
                    "request_id": (
                        request.request_id
                        if request is not None
                        else "unknown"
                    ),
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "error_code": getattr(exc, "code", None),
                }
            try:
                self._socket.send(json.dumps(response).encode("utf-8"))
            except Exception:
                break

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        self.stop()
        try:
            self._socket.close(linger=0)
        except Exception:
            pass
        try:
            self._context.term()
        except Exception:
            pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
