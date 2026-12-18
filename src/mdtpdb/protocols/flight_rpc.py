"""RPC surface between the Flight gateway and the coordinator."""

from __future__ import annotations

import json
import queue
import threading
import uuid

import zmq

from mdtpdb.core.rpc_codec import (
    decode_arrow_ipc,
    decode_value,
    encode_arrow_ipc,
    encode_value,
)
from mdtpdb.protocols.gateway_rpc import (
    GatewayRpcServer,
    RpcClientPool,
    _raise_gateway_error,
)


class _BinaryRpcClient:
    def __init__(self, endpoint: str, timeout_ms: int = 600_000) -> None:
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.REQ)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.setsockopt(zmq.RCVTIMEO, int(timeout_ms))
        self._socket.setsockopt(zmq.SNDTIMEO, int(timeout_ms))
        self._socket.connect(endpoint)

    def call(
        self,
        method: str,
        args: list,
        kwargs: dict,
        body: bytes = b"",
    ):
        request = {
            "protocol": 1,
            "request_id": uuid.uuid4().hex,
            "method": method,
            "args": [encode_value(item) for item in args],
            "kwargs": {
                key: encode_value(value) for key, value in kwargs.items()
            },
        }
        self._socket.send_multipart(
            [json.dumps(request).encode("utf-8"), bytes(body or b"")]
        )
        frames = self._socket.recv_multipart()
        header = json.loads(frames[0].decode("utf-8"))
        response_body = frames[1] if len(frames) > 1 else b""
        if not header.get("ok"):
            _raise_gateway_error(header)
        return decode_value(header.get("result")), response_body

    def close(self) -> None:
        try:
            self._socket.close(linger=0)
        except Exception:
            pass
        try:
            self._context.term()
        except Exception:
            pass


class BinaryRpcClientPool:
    """Lease binary request/reply sockets for bulk Arrow payloads."""

    def __init__(
        self,
        endpoints: list[str],
        timeout_ms: int = 600_000,
    ) -> None:
        if not endpoints:
            raise ValueError(
                "binary RPC client pool requires at least one endpoint"
            )
        self._clients = queue.Queue()
        for endpoint in endpoints:
            self._clients.put(_BinaryRpcClient(endpoint, timeout_ms))

    def call(self, method: str, *args, body: bytes = b"", **kwargs):
        client = self._clients.get()
        try:
            result = client.call(method, list(args), kwargs, body=body)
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


class FlightDataRpcServer:
    """Binary Arrow IPC channel for Flight query and ingestion batches."""

    def __init__(self, service, endpoint_count: int = 4) -> None:
        self._service = service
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
                name=f"mdtpdb-flight-data-rpc-{index}",
                daemon=True,
            )
            self._threads.append(thread)
            thread.start()

    def _serve_socket(self, socket) -> None:
        while not self._stop.is_set():
            try:
                frames = socket.recv_multipart()
            except zmq.Again:
                continue
            except Exception:
                break
            request = None
            try:
                request = json.loads(frames[0].decode("utf-8"))
                body = frames[1] if len(frames) > 1 else b""
                args = decode_value(request.get("args") or [])
                kwargs = decode_value(request.get("kwargs") or {})
                method = str(request.get("method") or "")
                if method == "query_next":
                    result = self._service.query_next(*args, **kwargs)
                    batch = result.get("batch")
                    result = {"has_batch": batch is not None}
                    response_body = (
                        encode_arrow_ipc(batch) if batch is not None else b""
                    )
                    # Drop the shared-memory view before serving the next
                    # request; otherwise a later session close cannot release
                    # the shared-memory segment.
                    batch = None
                elif method == "ingest_batch":
                    if len(args) != 1:
                        raise ValueError(
                            "ingest_batch expects one stream id"
                        )
                    table = decode_arrow_ipc(body) if body else None
                    self._service.ingest_batch(args[0], table)
                    table = None
                    result = None
                    response_body = b""
                else:
                    raise ValueError(
                        f"flight data RPC method '{method}' is not remotely callable"
                    )
                response = {
                    "protocol": 1,
                    "request_id": request.get("request_id"),
                    "ok": True,
                    "result": encode_value(result),
                }
            except Exception as exc:
                response = {
                    "protocol": 1,
                    "request_id": (
                        request.get("request_id")
                        if isinstance(request, dict)
                        else "unknown"
                    ),
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
                response_body = b""
            try:
                socket.send_multipart(
                    [
                        json.dumps(response).encode("utf-8"),
                        response_body,
                    ]
                )
            except Exception:
                break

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


class FlightRpcServer(GatewayRpcServer):
    _ALLOWED = {
        "action",
        "ingest_abort",
        "ingest_batch",
        "ingest_begin",
        "ingest_finish",
        "query_next",
        "query_start",
    }

    def _dispatch(self, method: str, args: list, kwargs: dict):
        if method not in self._ALLOWED:
            raise ValueError(f"flight RPC method '{method}' is not remotely callable")
        return getattr(self._server, method)(*args, **kwargs)


class FlightRpcBackend:
    """Gateway-side implementation of the FlightSessionService contract."""

    def __init__(
        self,
        endpoints: list[str],
        data_endpoints: list[str] | None = None,
    ) -> None:
        self._clients = RpcClientPool(list(endpoints))
        self._data = (
            BinaryRpcClientPool(list(data_endpoints))
            if data_endpoints
            else None
        )

    def action(self, action_type, body, session_id, token):
        return self._clients.call(
            "action",
            action_type,
            body,
            session_id,
            token,
        )

    def query_start(self, session_id, token, sql):
        return self._clients.call("query_start", session_id, token, sql)

    def query_next(self, session_id, token, ticket):
        if self._data is None:
            return self._clients.call(
                "query_next",
                session_id,
                token,
                ticket,
            )
        result, body = self._data.call(
            "query_next",
            session_id,
            token,
            ticket,
        )
        if result.get("has_batch"):
            return {"batch": decode_arrow_ipc(body)}
        return {"batch": None}

    def ingest_begin(self, payload, session_id, token, schema=None):
        return self._clients.call(
            "ingest_begin",
            payload,
            session_id,
            token,
            schema,
        )

    def ingest_batch(self, stream_id, table):
        if self._data is None:
            return self._clients.call("ingest_batch", stream_id, table)
        return self._data.call(
            "ingest_batch",
            stream_id,
            body=encode_arrow_ipc(table),
        )

    def ingest_finish(self, stream_id):
        return self._clients.call("ingest_finish", stream_id)

    def ingest_abort(self, stream_id):
        return self._clients.call("ingest_abort", stream_id)

    def close(self) -> None:
        self._clients.close()
        if self._data is not None:
            self._data.close()
