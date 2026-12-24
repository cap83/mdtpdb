# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL frontend proxy.

The proxy binds the public PG port and forwards client connections to riffq on
loopback.  It rewrites riffq's shared BackendKeyData ``(0, 0)`` with a unique
key per connection and handles PostgreSQL ``CancelRequest`` packets, which are
used by JDBC/DBeaver for their Cancel button.

In TLS mode the proxy requires the SSLRequest handshake and terminates TLS. In
plaintext mode it answers SSLRequest with ``N`` and forwards the following
StartupMessage unencrypted. In both modes a CancelRequest targets only the
connection that owns the matching backend key.
"""

from __future__ import annotations

import socket
import ssl
import struct
import threading

from mdtpdb.runtime.logger import log

SSL_REQUEST_CODE = 80877103
CANCEL_REQUEST_CODE = 80877102
STARTUP_CODE = 196608


def _error_response(message: str) -> bytes:
    payload = (
        b"SFATAL\x00"
        b"C08004\x00"
        b"M" + message.encode("utf-8") + b"\x00\x00"
    )
    return b"E" + struct.pack("!I", len(payload) + 4) + payload


def _read_exact(conn: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        block = conn.recv(size - len(chunks))
        if not block:
            break
        chunks.extend(block)
    return bytes(chunks)


def _pump(src: socket.socket, dst: socket.socket, on_backend_key=None) -> None:
    """Copy bytes, rewriting BackendKeyData with a proxy-unique key.

    riffq currently sends the same ``K`` payload (pid=0, secret=0) for every
    connection, so it cannot be used to identify a connection. The proxy
    replaces the key with a random per-connection pair and keeps the mapping
    for CancelRequest handling.
    """
    pending = bytearray()
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            pending.extend(data)

            while on_backend_key is not None and len(pending) >= 5:
                message_type = bytes(pending[0:1])
                length = int.from_bytes(pending[1:5], "big")
                frame_size = 1 + length
                if length < 4 or len(pending) < frame_size:
                    break
                if message_type == b"K" and length == 12:
                    pid, secret = struct.unpack("!ii", pending[5:frame_size])
                    replacement = on_backend_key(pid, secret)
                    if isinstance(replacement, tuple) and len(replacement) == 2:
                        frame = b"K" + struct.pack(
                            "!iii", 12, int(replacement[0]), int(replacement[1])
                        )
                    else:
                        frame = bytes(pending[:frame_size])
                    dst.sendall(frame)
                    del pending[:frame_size]
                    on_backend_key = None
                else:
                    dst.sendall(bytes(pending[:frame_size]))
                    del pending[:frame_size]

            if on_backend_key is None and pending:
                dst.sendall(bytes(pending))
                pending.clear()
    except OSError:
        pass
    finally:
        if pending:
            try:
                dst.sendall(bytes(pending))
            except OSError:
                pass
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class PgProxy:
    def __init__(
        self,
        host: str,
        port: int,
        backend_host: str,
        backend_port: int,
        cert_file: str | None = None,
        key_file: str | None = None,
        on_cancel=None,
        on_client=None,
        on_client_closed=None,
    ) -> None:
        self.backend_host = backend_host
        self.backend_port = backend_port
        self.address = f"{host}:{port}"
        self._on_client = on_client
        self._on_client_closed = on_client_closed
        self._tls_enabled = cert_file is not None or key_file is not None

        self._context = None
        if self._tls_enabled:
            if not cert_file or not key_file:
                raise ValueError("both cert_file and key_file are required for TLS")
            self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._context.minimum_version = ssl.TLSVersion.TLSv1_2
            self._context.load_cert_chain(cert_file, key_file)

        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind((host, port))
        self._listener.listen(128)
        self._stopped = threading.Event()
        self._cancel_lock = threading.Lock()
        self._on_cancel = on_cancel
        # (backend pid, secret) -> (frontend socket, internal riffq socket)
        self._cancel_keys: dict[tuple[int, int], tuple[socket.socket, socket.socket]] = {}

    def serve_forever(self) -> None:
        while not self._stopped.is_set():
            try:
                client, _ = self._listener.accept()
            except OSError:
                break
            threading.Thread(
                target=self._handle,
                args=(client,),
                name="mdtpdb-pg-proxy",
                daemon=True,
            ).start()

    def stop(self) -> None:
        self._stopped.set()
        try:
            self._listener.close()
        except OSError:
            pass

    def _cancel_backend(self, pid: int, secret: int) -> bool:
        """Cancel the query that owns this PostgreSQL backend key."""
        with self._cancel_lock:
            target = self._cancel_keys.get((pid, secret))
        if target is None:
            return False

        # Prefer cancelling the worker and keeping the client connection alive.
        # The proxy knows the internal riffq socket; the server can map its
        # local address back to the PG connection/session created by riffq.
        if self._on_cancel is not None:
            try:
                ip, port = target[1].getsockname()
                if self._on_cancel(ip, port):
                    log.info("pg: cancelled query for backend pid=%s", pid)
                    return True
            except Exception:
                log.exception("pg: targeted cancel failed; closing connection")

        log.info("pg: cancel request for backend pid=%s", pid)
        for sock in target:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        return True

    def _handle(self, client: socket.socket) -> None:
        tls = None
        frontend = client
        backend = None
        backend_local_port = None
        client_registered = False
        cancel_key = None

        def register_key(pid: int, secret: int):
            nonlocal cancel_key
            # Replace riffq's (0, 0) key with a unique pair so a CancelRequest
            # cannot target another connection when several are open.
            import secrets

            while True:
                candidate = (
                    secrets.randbits(31) + 1,
                    secrets.randbits(31) + 1,
                )
                with self._cancel_lock:
                    if candidate not in self._cancel_keys:
                        self._cancel_keys[candidate] = (frontend, backend)
                        cancel_key = candidate
                        return candidate

        try:
            client.settimeout(10)
            real_ip, real_port = client.getpeername()[:2]
            header = _read_exact(client, 8)
            if len(header) != 8:
                return

            length, code = struct.unpack("!ii", header)
            if length == 16 and code == CANCEL_REQUEST_CODE:
                rest = _read_exact(client, 8)
                if len(rest) == 8:
                    pid, secret = struct.unpack("!ii", rest)
                    self._cancel_backend(pid, secret)
                return

            startup = None
            if length == 8 and code == SSL_REQUEST_CODE:
                if self._tls_enabled:
                    client.sendall(b"S")
                    tls = self._context.wrap_socket(client, server_side=True)
                    tls.settimeout(10)
                    frontend = tls
                    startup = _read_exact(tls, 8)
                    if len(startup) != 8:
                        return
                    inner_length, inner_code = struct.unpack("!ii", startup)
                    if inner_length == 16 and inner_code == CANCEL_REQUEST_CODE:
                        rest = _read_exact(tls, 8)
                        if len(rest) == 8:
                            pid, secret = struct.unpack("!ii", rest)
                            self._cancel_backend(pid, secret)
                        return
                    if inner_length != 8 or inner_code != STARTUP_CODE:
                        return
                else:
                    # Plaintext fallback: the client follows with StartupMessage
                    # on the same socket. The pumps below forward it as-is.
                    client.sendall(b"N")
                    startup = None
            elif code == STARTUP_CODE:
                if self._tls_enabled:
                    client.sendall(_error_response("TLS is required"))
                    return
                startup = header
            else:
                return

            backend = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            backend.settimeout(10)
            backend.bind((self.backend_host, 0))
            backend_local_port = backend.getsockname()[1]
            if self._on_client is not None:
                try:
                    self._on_client(
                        backend_local_port,
                        real_ip,
                        real_port,
                    )
                    client_registered = True
                except Exception:
                    log.exception("pg: client peer registration failed")
            backend.connect((self.backend_host, self.backend_port))
            if startup is not None:
                backend.sendall(startup)
            backend.settimeout(None)
            frontend.settimeout(None)

            upstream = threading.Thread(
                target=_pump,
                args=(frontend, backend),
                name="mdtpdb-pg-proxy-up",
                daemon=True,
            )
            upstream.start()
            _pump(backend, frontend, register_key)
            upstream.join(timeout=5)
        except (OSError, ssl.SSLError):
            return
        finally:
            if client_registered and backend_local_port is not None:
                if self._on_client_closed is not None:
                    try:
                        self._on_client_closed(backend_local_port)
                    except Exception:
                        log.exception(
                            "pg: client peer cleanup failed"
                        )
            if cancel_key is not None:
                with self._cancel_lock:
                    current = self._cancel_keys.get(cancel_key)
                    if current is not None and current[0] is frontend:
                        self._cancel_keys.pop(cancel_key, None)
            for sock in (tls, backend, client):
                if sock is None:
                    continue
                try:
                    sock.close()
                except OSError:
                    pass
